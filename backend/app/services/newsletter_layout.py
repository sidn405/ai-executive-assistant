"""How a newsletter or flyer looks: as an email, as plain text, and as a page to print.

Every value is escaped. The body is plain text in which a line starting with "## " is a heading and
one starting with "- " is a list item; nothing else has a meaning, so no HTML can be written in it.
Mail programs ignore style sheets, so each part of the email carries its own style.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from html import escape
from typing import Literal

from app.models import Newsletter

Kind = Literal["heading", "list", "text"]


@dataclass(frozen=True)
class Sender:
    """What a newsletter shows of the business."""

    name: str
    address: str  # the law asks for a postal address in each one
    phone: str | None
    website: str | None
    accent: str  # checked by the database: #rrggbb
    logo_url: str | None


def blocks(body: str) -> list[tuple[Kind, list[str]]]:
    """Lines of text that follow each other are one paragraph, and items one list."""
    found: list[tuple[Kind, list[str]]] = []
    fresh = True
    for raw in body.splitlines():
        line = raw.strip()
        if not line:
            fresh = True
            continue
        kind: Kind = "text"
        if line.startswith("## "):
            kind, line = "heading", line[3:].strip()
        elif line.startswith("- "):
            kind, line = "list", line[2:].strip()
        if found and found[-1][0] == kind and kind != "heading" and not (fresh and kind == "text"):
            found[-1][1].append(line)
        else:
            found.append((kind, [line]))
        fresh = False
    return found


def text_on(colour: str) -> str:
    """Black or white, whichever is easier to read on the business's colour."""
    parts = [int(colour[i : i + 2], 16) / 255 for i in (1, 3, 5)]
    r, g, b = (c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in parts)
    light = 0.2126 * r + 0.7152 * g + 0.0722 * b
    return "#ffffff" if 1.05 / (light + 0.05) >= (light + 0.05) / 0.05 else "#000000"


def _body(body: str, *, align: str) -> str:
    out = []
    for kind, lines in blocks(body):
        if kind == "heading":
            out.append(
                f'<h2 style="margin:24px 0 8px;font-size:18px;line-height:1.3;color:#1f2933;'
                f'text-align:{align}">{escape(lines[0])}</h2>'
            )
        elif kind == "list":
            items = "".join(f'<li style="margin:0 0 6px">{escape(x)}</li>' for x in lines)
            out.append(
                f'<ul style="margin:0 0 16px;padding-left:22px;text-align:left">{items}</ul>'
            )
        else:
            words = "<br>".join(escape(x) for x in lines)
            out.append(f'<p style="margin:0 0 16px;text-align:{align}">{words}</p>')
    return "".join(out)


def email_html(
    newsletter: Newsletter, business: Sender, *, picture_url: str | None, unsubscribe_url: str
) -> str:
    n, e = newsletter, escape
    flyer = n.kind == "flyer"
    align = "center" if flyer else "left"
    name = e(business.name)
    head = (
        f'<img src="{e(business.logo_url)}" alt="{name}" height="48" '
        'style="display:inline-block;height:48px;width:auto;border:0">'
        if business.logo_url
        else f'<span style="font-size:18px;font-weight:bold">{name}</span>'
    )
    picture = (
        f'<img src="{e(picture_url)}" alt="{e(n.picture_text or "")}" width="600" '
        'style="display:block;width:100%;height:auto;border:0">'
        if picture_url
        else ""
    )
    heading = (
        f'<h1 style="margin:0 0 16px;font-size:{34 if flyer else 26}px;line-height:1.2;'
        f'color:#1f2933;text-align:{align}">{e(n.heading)}</h1>'
    )
    button = (
        f'<p style="margin:24px 0;text-align:{align}"><a href="{e(n.button_url)}" '
        f'style="display:inline-block;padding:12px 24px;border-radius:6px;font-weight:bold;'
        f"text-decoration:none;background:{business.accent};color:{text_on(business.accent)}"
        f'">{e(n.button_label or "")}</a></p>'
        if n.button_url
        else ""
    )
    contact = " · ".join(e(x) for x in (business.phone, business.website) if x)
    cell = "padding:24px 32px"
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{e(n.subject)}</title>
</head><body style="margin:0;padding:0;background:#f2f4f7">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:#f2f4f7">
<tr><td align="center" style="padding:16px 8px">
<table role="presentation" width="600" cellpadding="0" cellspacing="0" style="width:100%;\
max-width:600px;background:#ffffff;color:#1f2933;font-family:Helvetica,Arial,sans-serif;\
font-size:16px;line-height:1.5;border-top:6px solid {business.accent}">
<tr><td style="{cell};text-align:{align}">{head}</td></tr>
{f'<tr><td style="padding:0">{picture}</td></tr>' if picture else ""}
<tr><td style="{cell}">{heading}{_body(n.body, align=align)}{button}</td></tr>
<tr><td style="padding:20px 32px;border-top:1px solid #e4e7eb;font-size:13px;color:#52606d;\
text-align:{align}">{name}<br>{e(business.address)}{f"<br>{contact}" if contact else ""}
<p style="margin:12px 0 0">You get this because you agreed to hear from {name}.
<a href="{e(unsubscribe_url)}" style="color:#52606d">Unsubscribe</a></p></td></tr>
</table></td></tr></table></body></html>"""


def _plain(body: str) -> list[str]:
    out = []
    for kind, lines in blocks(body):
        out.append("\n".join(f"- {x}" for x in lines) if kind == "list" else "\n".join(lines))
    return out


def email_text(newsletter: Newsletter, business: Sender, *, unsubscribe_url: str) -> str:
    n = newsletter
    parts = [n.heading, *_plain(n.body)]
    if n.button_url:
        parts.append(f"{n.button_label}: {n.button_url}")
    contact: Sequence[str | None] = (
        business.name,
        business.address,
        business.phone,
        business.website,
    )
    parts.append("--\n" + "\n".join(x for x in contact if x))
    parts.append(
        f"You get this because you agreed to hear from {business.name}.\nTo stop: {unsubscribe_url}"
    )
    return "\n\n".join(parts)


# Text in points and the picture's height in millimetres, for a flyer that needs less or more room.
FLYER_SIZES = ((17, 95), (14, 85), (12, 75), (10, 60), (8.5, 45))


def _short(url: str) -> str:
    """A web address as people write it on paper."""
    return url.removeprefix("https://").removeprefix("http://").rstrip("/")


def flyer_page(
    newsletter: Newsletter,
    business: Sender,
    *,
    picture_url: str | None,
    size: float,
    picture_height: int,
) -> str:
    """A letter-size page to print."""
    n, e = newsletter, escape
    logo = f'<img class=logo src="{e(business.logo_url)}" alt="">' if business.logo_url else ""
    picture = f'<img class=picture src="{e(picture_url)}" alt="">' if picture_url else ""
    parts = []
    for kind, lines in blocks(n.body):
        if kind == "heading":
            parts.append(f"<h2>{e(lines[0])}</h2>")
        elif kind == "list":
            parts.append("<ul>" + "".join(f"<li>{e(x)}</li>" for x in lines) + "</ul>")
        else:
            parts.append(f"<p>{'<br>'.join(e(x) for x in lines)}</p>")
    link = (
        f"<p class=link>{e(n.button_label or '')}: {e(_short(n.button_url))}</p>"
        if n.button_url
        else ""
    )
    website = _short(business.website) if business.website else None
    contact = " · ".join(e(x) for x in (business.phone, website) if x)
    on = text_on(business.accent)
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><title>{e(n.heading)}</title>
<style>
@page {{ size: Letter; margin: 0 0 34mm;
  @bottom-center {{ content: element(foot); width: 100%; }} }}
body {{ margin: 0; font-family: "DejaVu Sans", "Helvetica", sans-serif; font-size: {size}pt;
  line-height: 1.45; color: #1f2933; text-align: center; }}
.top {{ padding: 9mm 16mm 6mm; font-size: 15pt; font-weight: bold;
  border-top: 5mm solid {business.accent}; }}
.logo {{ max-height: 18mm; max-width: 70mm; }}
.picture {{ display: block; margin: 0 auto; max-width: 100%; max-height: {picture_height}mm; }}
main {{ padding: 8mm 20mm 0; }}
h1 {{ margin: 0 0 6mm; font-size: {30 if len(n.heading) <= 60 else 22}pt; line-height: 1.15; }}
h2 {{ margin: .8em 0 .4em; font-size: 1.2em; }}
p {{ margin: 0 0 .7em; }}
ul {{ display: inline-block; margin: 0 0 .7em; text-align: left; }}
.link {{ font-weight: bold; }}
footer {{ position: running(foot); height: 28mm; background: {business.accent}; color: {on};
  font-size: 11pt; padding-top: 6mm; text-align: center; }}
footer strong {{ font-size: 14pt; }}
</style></head><body>
<footer><strong>{e(business.name)}</strong><br>{contact}<br>{e(business.address)}</footer>
<div class=top>{logo or e(business.name)}</div>
{picture}
<main><h1>{e(n.heading)}</h1>{"".join(parts)}{link}</main>
</body></html>"""
