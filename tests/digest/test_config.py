import pytest

from ypka.digest import config


def test_the_defaults_need_only_projects(tmp_path):
    (tmp_path / "config.toml").write_text('projects = ["alpha", "other", "beta"]\n')
    c = config.load(tmp_path)
    assert c.projects == ("alpha", "beta")  # "other" is always there
    assert c.ollama == "http://127.0.0.1:11434"
    assert c.writer != c.checker


@pytest.mark.parametrize(
    "text",
    [
        None,
        "projects = [",
        "projects = []",
        'projects = "alpha"',
        "projects = [1]",
        'projects = ["a"]\nwriter = 3',
        'projects = ["a"]\nwritter = "typo"',
        'projects = ["a"]\nwriter = ["x"]',
        'projects = ["a"]\nrepositories = "acme/a"',
        'projects = ["a"]\nrepositories = ["a"]',
        'projects = ["a"]\nrepositories = ["acme/a?x"]',
        'projects = ["a"]\nignore_authors = [1]',
    ],
)
def test_a_config_that_cannot_be_used_says_where_it_is(tmp_path, text):
    if text is not None:
        (tmp_path / "config.toml").write_text(text)
    with pytest.raises(ValueError, match=r"config\.toml"):
        config.load(tmp_path)


def test_the_repositories_github_is_asked_about(tmp_path):
    text = 'projects = ["a"]\nrepositories = ["acme/a"]\nignore_authors = ["robot[bot]"]\n'
    (tmp_path / "config.toml").write_text(text)
    c = config.load(tmp_path)
    assert (c.repositories, c.ignore_authors) == (("acme/a",), ("robot[bot]",))
