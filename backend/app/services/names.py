"""Whether two people's names are the same person's, as far as a name can tell."""

import re


def _words(name: str) -> list[str]:
    return re.sub(r"[^\w\s'-]", " ", name.casefold()).split()


def names_differ(saved: str | None, said: str | None) -> bool:
    """Whether a caller's name points at someone other than the saved customer. A name that
    only adds to the other ("Jason" and "Jason Reyes") is the same person."""
    first, second = _words(saved or ""), _words(said or "")
    if not first or not second:
        return False
    shorter, longer = sorted((first, second), key=len)
    return longer[: len(shorter)] != shorter
