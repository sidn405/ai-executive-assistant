import pytest
from pydantic import SecretStr, ValidationError

from migrations.release import ReleaseSettings

GOOD = SecretStr("0123456789abcdef" * 3)
ADMIN = SecretStr("postgresql://postgres:x@db/postgres")


def test_generated_passwords_are_accepted() -> None:
    ReleaseSettings(admin_database_url=ADMIN, vea_owner_password=GOOD, vea_app_password=GOOD)


@pytest.mark.parametrize("password", ["", "abc123", "0123456789abcdef" * 2 + "'; DROP ROLE x; --"])
def test_other_passwords_never_reach_sql_or_the_error(password: str) -> None:
    with pytest.raises(ValidationError, match="0-9 and a-f only") as caught:
        ReleaseSettings(
            admin_database_url=ADMIN,
            vea_owner_password=GOOD,
            vea_app_password=SecretStr(password),
        )
    assert not password or password not in str(caught.value)
