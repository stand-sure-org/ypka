import pytest

from tests.github.fakes import FakeGitHub


@pytest.fixture
def hub():
    fake = FakeGitHub()
    yield fake
    fake.close()
