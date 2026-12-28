import pytest

from tests.github.fakes import FakeGitHub
from ypka.digest.store import Store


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
