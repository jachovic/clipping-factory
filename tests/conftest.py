import os
import tempfile

# Isolated data dir + SQLite DB for the whole test session (must be set before importing factory).
_TMP = tempfile.mkdtemp(prefix="factory-test-")
os.environ["FACTORY_DATA_DIR"] = _TMP
os.environ.pop("DATABASE_URL", None)
if os.environ.get("TEST_DATABASE_URL"):          # run the same suite against PostgreSQL (production setup)
    os.environ["DATABASE_URL"] = os.environ["TEST_DATABASE_URL"]
os.environ["TELEGRAM_OWNER_ID"] = "4242"
os.environ["REELS_VOICE"] = "0"                    # no 60 MB voice download in tests (test_reels opts in locally)
for k in ("TELEGRAM_BOT_TOKEN", "CRAYO_API_KEY", "WHOP_USER_TOKEN", "DASHBOARD_TOKEN"):
    os.environ.pop(k, None)

import pytest  # noqa: E402

from factory.models import Base, engine, init_db  # noqa: E402


@pytest.fixture(autouse=True)
def restore_environ():
    """Setup-page saves write os.environ directly (that's the feature); keep tests from leaking keys."""
    saved = dict(os.environ)
    yield
    os.environ.clear()
    os.environ.update(saved)


@pytest.fixture(autouse=True)
def fresh_db():
    import shutil
    from factory.config import settings
    Base.metadata.drop_all(engine)
    init_db()
    shutil.rmtree(settings.data_dir / "inbox", ignore_errors=True)   # campaign ids restart at 1 in every test
    yield


@pytest.fixture
def s():
    from factory.ops import session
    with session() as sess:
        yield sess
