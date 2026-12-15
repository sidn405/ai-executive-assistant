"""Run as its own process by `read_pages`: a PDF on stdin, its pages' text as JSON on stdout."""

import io
import json
import logging
import sys

MEMORY_LIMIT = 1024 * 1024 * 1024  # 1 GiB


def main() -> None:
    from app.integrations.pypdf import MAX_CHARACTERS, MAX_PAGES

    try:
        import resource

        resource.setrlimit(resource.RLIMIT_AS, (MEMORY_LIMIT, MEMORY_LIMIT))
    except (ImportError, ValueError, OSError):  # not every system allows it (macOS)
        pass
    logging.disable(logging.CRITICAL)  # pypdf warns about damaged files; only the text matters

    from pypdf import PdfReader

    def finish(result: dict[str, object]) -> None:
        sys.stdout.write(json.dumps(result))

    try:
        reader = PdfReader(io.BytesIO(sys.stdin.buffer.read()))
        if reader.is_encrypted and not reader.decrypt(""):
            return finish({"error": "encrypted"})
        if len(reader.pages) > MAX_PAGES:
            return finish({"error": "too_many_pages"})
        pages: list[str] = []
        total = 0
        for page in reader.pages:
            text = page.extract_text() or ""
            total += len(text)
            if total > MAX_CHARACTERS:
                return finish({"error": "too_much_text"})
            pages.append(text)
    except Exception:
        return finish({"error": "unreadable"})
    return finish({"pages": pages})


if __name__ == "__main__":
    main()
