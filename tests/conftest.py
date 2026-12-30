import os

import pytest

from scripts import push_checks
from tests.github.fakes import FakeGitHub
from ypka.digest.store import Store


def pytest_report_header() -> str | None:
    if "CI" in os.environ or push_checks.installed():
        return None
    return "WARNING: this clone has no push checks. Run: python3 scripts/push_checks.py install"


@pytest.fixture
def hub():
    fake = FakeGitHub()
    yield fake
    fake.close()


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path)
    yield s
    s.close()
