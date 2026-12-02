"""Multi-part archive filename detection, grouping, and sorting.

Handles real-world naming schemes across RAR, ZIP, and 7-Zip split volumes:
  - robloxpart01.rar, robloxpart02.rar ...
  - robloxpart1.zip, robloxpart2.zip ...
  - game.part01.rar, game.part02.rar ...
  - game.part1.rar, game.part2.rar ...
  - archive.zip.001, archive.zip.002 ...
  - archive.7z.001, archive.7z.002 ...
  - archive.r00, archive.r01, archive.rar
  - archive.z01, archive.z02, archive.zip
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, List, Optional


@dataclass(frozen=True)
class ArchivePartInfo:
    filename: str
    group_name: str
    archive_format: str  # "rar" | "zip" | "7z" | "split"
    part_number: int
    is_multipart: bool
    is_first_volume: bool


@dataclass
class ArchiveGroup:
    group_name: str
    archive_format: str
    parts: List[ArchivePartInfo] = field(default_factory=list)

    @property
    def first_volume_filename(self) -> Optional[str]:
        if not self.parts:
            return None
        sorted_parts = sorted(self.parts, key=lambda p: (not p.is_first_volume, p.part_number, p.filename.lower()))
        return sorted_parts[0].filename

    @property
    def ordered_filenames(self) -> List[str]:
        return [p.filename for p in sorted(self.parts, key=lambda p: (p.part_number, p.filename.lower()))]

    def missing_part_numbers(self) -> List[int]:
        if len(self.parts) <= 1 and not any(p.is_multipart for p in self.parts):
            return []
        nums = sorted({p.part_number for p in self.parts if p.part_number > 0})
        if not nums:
            return []
        highest = nums[-1]
        present = set(nums)
        return [n for n in range(1, highest + 1) if n not in present]


# Regex patterns ordered from most specific to most general:

# 1. Explicit `.zip.001` / `.7z.001` / `.rar.001`
_RE_EXT_NUMERIC = re.compile(
    r"^(?P<base>.+?)\.(?P<fmt>zip|7z|rar)\.(?P<num>\d{2,5})$",
    re.IGNORECASE,
)

# 2. Dot-separated or underscore/dash/concatenated `part01` / `part1` before `.rar` / `.zip` / `.7z`
# Examples:
#   eldenringpart05.rar -> base="eldenring", num=5, fmt="rar"
#   robloxpart1.zip     -> base="roblox", num=1, fmt="zip"
#   game.part01.rar     -> base="game", num=1, fmt="rar"
#   game_part_02.7z     -> base="game", num=2, fmt="7z"
_RE_PART_ARCHIVE = re.compile(
    r"^(?P<base>.+?)[._\-\s]*part[._\-\s]*(?P<num>\d{1,5})\.(?P<fmt>rar|zip|7z)$",
    re.IGNORECASE,
)

# 3. Split ZIP legacy volumes: `game.z01`, `game.z02` (where final volume is `game.zip`)
_RE_SPLIT_Z = re.compile(
    r"^(?P<base>.+?)\.z(?P<num>\d{2,4})$",
    re.IGNORECASE,
)

# 4. Old-style split RAR volumes: `game.r00`, `game.r01` (where first volume is `game.rar`)
_RE_SPLIT_R = re.compile(
    r"^(?P<base>.+?)\.r(?P<num>\d{2,4})$",
    re.IGNORECASE,
)

# 5. Generic raw split `.001`, `.002`
_RE_RAW_SPLIT = re.compile(
    r"^(?P<base>.+?)\.(?P<num>\d{3,5})$",
    re.IGNORECASE,
)

# 6. Single-file archive `.rar`, `.zip`, `.7z`
_RE_SINGLE_ARCHIVE = re.compile(
    r"^(?P<base>.+?)\.(?P<fmt>rar|zip|7z)$",
    re.IGNORECASE,
)


def _clean_group_name(raw: str) -> str:
    cleaned = raw.strip(" ._-")
    return cleaned if cleaned else raw


def parse_archive_part(filename: str) -> Optional[ArchivePartInfo]:
    """Inspect a filename (without directory) and return structured multi-part info, or None if not an archive."""
    name = os.path.basename(filename.strip())
    if not name:
        return None

    m = _RE_EXT_NUMERIC.match(name)
    if m:
        num = int(m.group("num"))
        return ArchivePartInfo(
            filename=name,
            group_name=_clean_group_name(m.group("base")),
            archive_format=m.group("fmt").lower(),
            part_number=num,
            is_multipart=True,
            is_first_volume=(num == 1),
        )

    m = _RE_PART_ARCHIVE.match(name)
    if m:
        num = int(m.group("num"))
        return ArchivePartInfo(
            filename=name,
            group_name=_clean_group_name(m.group("base")),
            archive_format=m.group("fmt").lower(),
            part_number=num,
            is_multipart=True,
            is_first_volume=(num == 1),
        )

    m = _RE_SPLIT_Z.match(name)
    if m:
        num = int(m.group("num"))
        return ArchivePartInfo(
            filename=name,
            group_name=_clean_group_name(m.group("base")),
            archive_format="zip",
            part_number=num,
            is_multipart=True,
            is_first_volume=False,  # For .z01/.zip, the .zip directory header or 7z on .zip/.z01 is needed
        )

    m = _RE_SPLIT_R.match(name)
    if m:
        num = int(m.group("num"))
        # In old RAR naming: .rar is part 1, .r00 is part 2, .r01 is part 3
        return ArchivePartInfo(
            filename=name,
            group_name=_clean_group_name(m.group("base")),
            archive_format="rar",
            part_number=num + 2,
            is_multipart=True,
            is_first_volume=False,
        )

    m = _RE_SINGLE_ARCHIVE.match(name)
    if m:
        fmt = m.group("fmt").lower()
        return ArchivePartInfo(
            filename=name,
            group_name=_clean_group_name(m.group("base")),
            archive_format=fmt,
            part_number=1,
            is_multipart=False,
            is_first_volume=True,
        )

    m = _RE_RAW_SPLIT.match(name)
    if m:
        num = int(m.group("num"))
        return ArchivePartInfo(
            filename=name,
            group_name=_clean_group_name(m.group("base")),
            archive_format="split",
            part_number=num,
            is_multipart=True,
            is_first_volume=(num == 1),
        )

    return None


def group_archive_files(filenames: Iterable[str]) -> List[ArchiveGroup]:
    """Group a list of filenames into logical multi-part archives.

    Correctly pairs `.z01` + `.zip` and `.r00` + `.rar` into unified multi-part groups.
    """
    parsed: List[ArchivePartInfo] = []
    for fn in filenames:
        info = parse_archive_part(fn)
        if info is not None:
            parsed.append(info)

    by_key: dict[tuple[str, str], List[ArchivePartInfo]] = {}
    for item in parsed:
        key = (item.group_name.lower(), item.archive_format)
        by_key.setdefault(key, []).append(item)

    groups: List[ArchiveGroup] = []
    for (_, fmt), items in by_key.items():
        # Reconcile split `.z01` + `.zip`: in WinZip/7-Zip split zip, `.z01`..`.zNN` precede `.zip` (which is the last volume, yet 7-Zip opens `.zip` or `.z01`).
        has_split_z = any(
            _RE_SPLIT_Z.match(i.filename) is not None for i in items
        )
        has_split_r = any(
            _RE_SPLIT_R.match(i.filename) is not None for i in items
        )

        adjusted: List[ArchivePartInfo] = []
        if has_split_z and fmt == "zip":
            max_z = max(
                (i.part_number for i in items if _RE_SPLIT_Z.match(i.filename)),
                default=0,
            )
            for i in items:
                if i.filename.lower().endswith(".zip"):
                    # In split zip, the .zip contains the central directory and is the entry point for 7z/WinRAR
                    adjusted.append(
                        ArchivePartInfo(
                            filename=i.filename,
                            group_name=i.group_name,
                            archive_format="zip",
                            part_number=max_z + 1,
                            is_multipart=True,
                            is_first_volume=True,
                        )
                    )
                else:
                    adjusted.append(i)
        elif has_split_r and fmt == "rar":
            for i in items:
                if i.filename.lower().endswith(".rar"):
                    adjusted.append(
                        ArchivePartInfo(
                            filename=i.filename,
                            group_name=i.group_name,
                            archive_format="rar",
                            part_number=1,
                            is_multipart=True,
                            is_first_volume=True,
                        )
                    )
                else:
                    adjusted.append(i)
        else:
            adjusted = items

        adjusted.sort(key=lambda p: (p.part_number, p.filename.lower()))
        groups.append(
            ArchiveGroup(
                group_name=adjusted[0].group_name,
                archive_format=fmt,
                parts=adjusted,
            )
        )

    groups.sort(key=lambda g: g.group_name.lower())
    return groups


def resolve_first_volume_path(staging_dir: Path, part_filenames: List[str]) -> Optional[Path]:
    """Given the part filenames of a batch inside `staging_dir`, return the entry-point volume to pass to 7z/unrar."""
    groups = group_archive_files(part_filenames)
    if not groups:
        return None
    first_name = groups[0].first_volume_filename
    if not first_name:
        return None
    candidate = staging_dir / first_name
    if candidate.exists():
        return candidate
    # Fallback to lowest existing part
    for name in groups[0].ordered_filenames:
        p = staging_dir / name
        if p.exists():
            return p
    return None
