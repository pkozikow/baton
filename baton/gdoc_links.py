"""Local Google Doc metadata shared by status and the optional gdoc commands."""

import json
from pathlib import Path, PurePosixPath
import re

from .errors import ProjectError


LINKS_FILE = "gdoc-links.json"


def doc_url(document_id: str) -> str:
    return f"https://docs.google.com/document/d/{document_id}/edit"


def read_links(path: Path) -> list[dict[str, str]]:
    try:
        if path.is_symlink():
            raise ProjectError(f"Refusing a symlinked {path}")
        links = json.loads(path.read_text())["links"]
        if not isinstance(links, list):
            raise TypeError
        paths: set[str] = set()
        documents: set[str] = set()
        for link in links:
            name, document = link["path"], link["document_id"]
            if (not isinstance(name, str) or not name.endswith(".md") or "\0" in name
                    or not isinstance(document, str) or not re.fullmatch(r"[\w-]+", document)):
                raise ValueError
            relative = PurePosixPath(name)
            if (relative.is_absolute() or ".." in relative.parts or relative.as_posix() != name
                    or name in paths or document in documents):
                raise ValueError
            paths.add(name)
            documents.add(document)
    except FileNotFoundError:
        return []
    except OSError as error:
        raise ProjectError(f"Cannot read {path}: {error}") from error
    except (ValueError, KeyError, TypeError) as error:
        raise ProjectError(f"Malformed {path}. Fix or restore it from Git.") from error
    return [{"path": link["path"], "document_id": link["document_id"]} for link in links]
