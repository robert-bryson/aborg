"""Download audiobook loans from Libby/OverDrive via odmpy."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path


@dataclass
class LibbyLoan:
    """Represents a single audiobook loan from Libby."""

    id: str
    title: str
    author: str
    index: int  # 1-based position in loan list


@dataclass
class FetchResult:
    """Result of a fetch operation."""

    loan: LibbyLoan
    download_dir: Path
    success: bool
    message: str = ""


def _odmpy_cmd() -> list[str]:
    """Return the base command list to invoke odmpy, or raise if not installed."""
    try:
        proc = subprocess.run(
            [sys.executable, "-m", "odmpy", "--version"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        if proc.returncode == 0:
            return [sys.executable, "-m", "odmpy"]
    except (OSError, subprocess.SubprocessError):
        pass
    raise FileNotFoundError(
        'odmpy is not installed. Use Python 3.11.5 or later and run uv pip install ".[libby]"'
    )


def _settings_dir(libby_settings: Path) -> Path:
    """Ensure the Libby settings directory exists and return it."""
    libby_settings.mkdir(parents=True, exist_ok=True)
    return libby_settings


def check_odmpy() -> bool:
    """Return True if odmpy is available in the current Python environment."""
    try:
        _odmpy_cmd()
        return True
    except FileNotFoundError:
        return False


def is_authenticated(settings_folder: Path) -> bool:
    """Return True if a Libby identity file exists (user has synced before)."""
    return (settings_folder / "libby.json").exists()


def libby_setup(settings_folder: Path, code: str) -> tuple[bool, str]:
    """Authenticate with Libby using an 8-digit setup code.

    This runs ``odmpy libby --check`` after syncing to verify.
    Returns ``(success, message)``.
    """
    if not code.isdigit() or len(code) != 8:
        return False, "Setup code must be exactly 8 digits."

    settings = _settings_dir(settings_folder)

    # odmpy doesn't have a dedicated "sync" CLI command — the LibbyClient
    # is used internally.  We use its Python API directly for the setup step.
    try:
        from odmpy.libby import LibbyClient  # type: ignore[import-untyped]

        client = LibbyClient(settings_folder=str(settings))
        client.get_chip()
        client.clone_by_code(code)
        return True, "Libby account linked successfully."
    except (OSError, RuntimeError, ValueError, KeyError) as exc:
        return False, f"Libby setup failed: {exc}"


def list_loans(settings_folder: Path) -> list[LibbyLoan]:
    """Export current audiobook loans as a list of ``LibbyLoan`` objects.

    Uses ``odmpy libby --exportloans`` in non-interactive mode.
    """
    settings = _settings_dir(settings_folder)
    odmpy = _odmpy_cmd()

    # Keep exported account data in a unique temporary directory and guarantee
    # cleanup on subprocess, I/O, or JSON parsing failures.
    with tempfile.TemporaryDirectory(prefix="aborg-loans-", dir=settings) as temp_dir:
        loans_file = Path(temp_dir) / "loans.json"
        cmd = [
            *odmpy,
            "libby",
            "--settings",
            str(settings),
            "--exportloans",
            str(loans_file),
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        if proc.returncode != 0:
            raise RuntimeError(f"odmpy export failed: {proc.stderr.strip()}")

        if not loans_file.exists():
            return []

        raw = json.loads(loans_file.read_text(encoding="utf-8"))

    if not isinstance(raw, list):
        return []

    results: list[LibbyLoan] = []
    idx = 0
    for entry in raw:
        if not isinstance(entry, dict):
            continue
        # Only include audiobook loans that can be downloaded
        format_data = entry.get("formats")
        if not isinstance(format_data, list):
            continue
        formats = [f.get("id", "") for f in format_data if isinstance(f, dict)]
        if "audiobook-mp3" not in formats:
            continue
        identifier = entry.get("id")
        if type(identifier) not in {str, int} or not str(identifier).strip():
            continue
        idx += 1
        title = entry.get("title")
        author = entry.get("firstCreatorName")
        title = title if isinstance(title, str) and title.strip() else "Unknown Title"
        author = author if isinstance(author, str) and author.strip() else "Unknown Author"
        loan_id = str(identifier)
        results.append(LibbyLoan(id=loan_id, title=title, author=author, index=idx))

    return results


def download_loan(
    settings_folder: Path,
    download_dir: Path,
    loan: LibbyLoan,
    *,
    merge: bool = False,
    merge_format: str = "m4b",
    chapters: bool = True,
    keep_cover: bool = True,
    book_folder_format: str = "%(Author)s - %(Title)s",
) -> FetchResult:
    """Download a single audiobook loan via odmpy.

    Uses ``odmpy libby --selectid`` in non-interactive mode for automation.
    """
    settings = _settings_dir(settings_folder)
    odmpy = _odmpy_cmd()
    download_dir.mkdir(parents=True, exist_ok=True)

    cmd = [
        *odmpy,
        "--retry",
        "3",
        "libby",
        "--settings",
        str(settings),
        "--direct",
        "-d",
        str(download_dir),
        "--selectid",
        loan.id,
        "--bookfolderformat",
        book_folder_format,
    ]

    if chapters:
        cmd.append("-c")
    if keep_cover:
        cmd.append("-k")
    if merge:
        cmd.extend(["-m", "--mergeformat", merge_format])

    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=1800)

    if proc.returncode != 0:
        return FetchResult(
            loan=loan,
            download_dir=download_dir,
            success=False,
            message=proc.stderr.strip() or "Download failed (unknown error).",
        )

    return FetchResult(
        loan=loan,
        download_dir=download_dir,
        success=True,
        message=f"Downloaded to {download_dir}",
    )


def download_latest(
    settings_folder: Path,
    download_dir: Path,
    count: int = 1,
    *,
    merge: bool = False,
    merge_format: str = "m4b",
    chapters: bool = True,
    keep_cover: bool = True,
    book_folder_format: str = "%(Author)s - %(Title)s",
) -> tuple[bool, str]:
    """Download the latest *count* loans non-interactively.

    Returns ``(success, output_or_error)``.
    """
    settings = _settings_dir(settings_folder)
    odmpy = _odmpy_cmd()
    download_dir.mkdir(parents=True, exist_ok=True)

    cmd = [
        *odmpy,
        "--retry",
        "3",
        "libby",
        "--settings",
        str(settings),
        "--direct",
        "-d",
        str(download_dir),
        "--latest",
        str(count),
        "--bookfolderformat",
        book_folder_format,
    ]

    if chapters:
        cmd.append("-c")
    if keep_cover:
        cmd.append("-k")
    if merge:
        cmd.extend(["-m", "--mergeformat", merge_format])

    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=1800)

    if proc.returncode != 0:
        return False, proc.stderr.strip() or "Download failed."

    return True, proc.stdout.strip()
