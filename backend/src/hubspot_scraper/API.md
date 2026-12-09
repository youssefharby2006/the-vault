# HubSpot Knowledge Base Scraper API

The scraper discovers English HubSpot knowledge-base articles, classifies them
under HubSpot's main topics, extracts clean Markdown, and writes one file per
article to `hubspot_knowledge_scrapped_md/`.

## Setup and CLI

The scraper moved from `web_scrapping/hubspot_knowledge_base/` at the
repository root into `backend/src/hubspot_scraper/`, because the Docker build
context is `./backend` and the weekend refresh imports it
(`refresh/sweep.py`). It has no dependencies of its own any more: they come
with the backend's. Run everything below from `backend/`.

```powershell
Set-Location backend
.\.venv\Scripts\python.exe -m pip install -r .\requirements.txt
```

### Run the full pipeline and fetch all possible articles

Run this from `backend/`. There is no `--limit`, `--unlabelled infer`
keeps articles whose topic can be inferred, and `--force` fetches every
selected article even when its output file already exists:

```powershell
$env:PYTHONPATH='src'; .\.venv\Scripts\python.exe -m src.scrape_knowledge --unlabelled infer --force
```

Articles that cannot be mapped to any main topic are intentionally dropped.
To fetch all possible articles while preserving existing files, omit
`--force`; existing outputs will be skipped:

```powershell
$env:PYTHONPATH='src'; .\.venv\Scripts\python.exe -m src.scrape_knowledge --unlabelled infer
```

For a small smoke test instead:

```powershell
$env:PYTHONPATH='src'; .\.venv\Scripts\python.exe -m src.scrape_knowledge --limit 20 --unlabelled infer
```

Options:

| Option | Behavior |
|---|---|
| `--limit N` | Process at most `N` classified articles. |
| `--force` | Re-fetch files that already exist. |
| `--clean` | Remove the output tree before writing. |
| `--list-only` | Discover and classify without fetching article pages. |
| `--unlabelled infer\|skip\|ask` | Keep inferred articles, drop them, or prompt when the threshold is exceeded. |

## Python API

Import from `hubspot_scraper`, with `backend/src` on the path:

```python
from hubspot_scraper import (
    classify,
    discover,
    extract,
    fetch,
    render,
    scrape_first_n,
)
```

The pipeline is:

```text
discover(client) -> classify(articles, topics) -> fetch(client, url)
                 -> extract(html, url) -> render(article, extracted)
```

Core return types are `Article`, `Classification`, and `Extracted`. Network
functions are asynchronous and must be called with `await`.

For a simple in-memory scrape, `scrape_first_n` returns rendered Markdown and
does not write files:

```python
import asyncio

markdown_articles = asyncio.run(scrape_first_n(5))
```
