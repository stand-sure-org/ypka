Your Personal Knowledge Assistant (ypka)
pronunciation "Yippee-ki-yay"

## Modules

**digest** (in build): a daily page of what is waiting on you, what was done, decided and is still open.
See [the design](.specify/features/standup-digest/DESIGN.md).

```
uv sync --group dev
uv run pytest
fnox exec -- uv run ypka digest           # collect, then write the page (needs SeeSaw's consumer password)
uv run ypka digest status                 # counts only
```

`collect` and `page` run each half alone. The page needs [Ollama](https://ollama.com) with two local models,
and `~/Library/Application Support/ypka/digest/config.toml`:

```toml
projects = ["my-project", "another"]
# writer = "qwen3-coder:30b"
# checker = "gemma4:latest"

# Optional: ask GitHub for names and states, and for open pull requests that await you
# repositories = ["my-org/my-project"]
# ignore_authors = ["dependabot[bot]"]

# Optional: let an agent read the pages. Only for an agent whose model runs on this computer
# agents = "local"
```

An agent then starts `ypka digest serve`, an MCP server on stdin and stdout that can only read.

**github**: says what GitHub knows about pull requests and issues, over MCP (`python -m ypka.github`). It only
reads. Give it a [fine-grained token](https://github.com/settings/personal-access-tokens) of its own, with
read access to Pull requests and Issues and nothing more, as `YPKA_GITHUB_TOKEN`. Such a token covers one
owner; for another owner, add `YPKA_GITHUB_TOKEN_<OWNER>` (capitals, `-` written as `_`).

## License

[Apache 2.0](LICENSE). The license covers the code, not the name or logo: see [TRADEMARK.md](TRADEMARK.md).
