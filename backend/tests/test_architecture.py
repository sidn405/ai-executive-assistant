"""Vendor SDKs may only be imported by their own adapter."""

import ast
from pathlib import Path

APP = Path(__file__).resolve().parents[1] / "app"
VENDORS = {
    "anthropic": "anthropic",
    "resend": "resend",
    "twilio": "twilio",
    "stripe": "stripe",
    "boto3": "aws",
    "googleapiclient": "google",
    "msgraph": "microsoft",
    "weasyprint": "weasyprint",
    "PIL": "weasyprint",  # Pillow, for logos on documents
    "pypdf": "pypdf",
    "voyageai": "voyage",  # not used: the adapter calls the web API
    "icalendar": "ical",  # calendar data from outside is read in one place
    "dateutil": "ical",
}


def vendor_imports(source: str) -> set[str]:
    found: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            found |= {alias.name.split(".")[0] for alias in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            found.add(node.module.split(".")[0])
    return found & VENDORS.keys()


def test_detector_finds_vendor_imports() -> None:
    assert vendor_imports("from anthropic import AsyncAnthropic") == {"anthropic"}
    assert vendor_imports("from app.integrations.anthropic import x") == set()


def test_vendor_sdks_stay_inside_their_adapters() -> None:
    violations = [
        f"{path.relative_to(APP)} imports {vendor}"
        for path in APP.rglob("*.py")
        for vendor in vendor_imports(path.read_text())
        if path.relative_to(APP).parts[:2] != ("integrations", VENDORS[vendor])
    ]
    assert violations == []


def test_only_the_database_module_opens_sessions() -> None:
    """Anything else could run a query without tenant context."""
    openers = {"create_async_engine", "async_sessionmaker", "create_engine", "sessionmaker"}
    violations = [
        str(path.relative_to(APP))
        for path in APP.rglob("*.py")
        if path != APP / "database.py"
        for node in ast.walk(ast.parse(path.read_text()))
        if (isinstance(node, ast.alias) and node.name in openers)
        or (isinstance(node, ast.Attribute) and node.attr in openers | {"_engine", "_sessions"})
    ]
    assert violations == []


def test_routes_reach_business_data_only_through_the_membership_check() -> None:
    """`tenant_session` trusts its caller, so each new use is a security decision."""
    users = {
        str(path.relative_to(APP))
        for path in APP.rglob("*.py")
        for node in ast.walk(ast.parse(path.read_text()))
        if isinstance(node, ast.Attribute) and node.attr == "tenant_session"
    }
    # services/business.py creates a business, when there is no membership to check yet.
    # services/calls.py answers a call, for the business that owns the signed, dialled number.
    # services/numbers.py connects numbers for the site's operator, audited, from the command line.
    # services/knowledge_documents.py indexes a document in a background job, for the business
    # the job row belongs to; that row was written under the uploader's membership check.
    # services/calendar_sync.py syncs a calendar in a background job, for the business the job
    # row belongs to; the connection was made under the owner's membership check.
    # services/plans.py sets a business's plan for the site's operator, audited, likewise.
    # services/payments.py checks a paid plan after a signed notice, and in background jobs for the
    # business the job row belongs to.
    # services/newsletter_delivery.py ends a pause for the operator, likewise unlocked and logged.
    # services/zapier.py opens the business whose key was given, and no other.
    # services/people.py finds an invitation by the 256-bit token in its link, and sends one in a
    # background job for the business the job row belongs to.
    # services/platform.py opens one business for the operator, unlocked, with a reason, logged.
    # services/leaving.py emails a closed business's owners and erases one, in background jobs for
    # the business the job row belongs to. The database refuses to erase one that isn't due.
    assert users == {
        "auth/tenancy.py",
        "services/business.py",
        "services/calendar_sync.py",
        "services/calls.py",
        "services/knowledge_documents.py",
        "services/leaving.py",
        "services/newsletter_delivery.py",
        "services/numbers.py",
        "services/payments.py",
        "services/people.py",
        "services/plans.py",
        "services/platform.py",
        "services/zapier.py",
    }
