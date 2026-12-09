# Ingestion spike, week one

**Superseded. Nothing here runs, and nothing in the product imports it.** It is
kept because it is the record of how the corpus was first collected, and
because the developer-documentation URL list it holds is the provenance of 313
of the indexed documents.

It was called `vault-core/` until the production-hardening pass renamed it.
That name read like the heart of the system; it is the opposite, and a new
owner opening the repository should be able to tell at a glance.

## What it was

The first end-to-end pass at ingestion, written before any of it had a home:

| Path | What it did |
|---|---|
| `ingestion/data_apis/hubspot_dev_links.py` | Read `https://developers.hubspot.com/docs/llms.txt` and wrote every `.md` link to `data_links/hubspot_dev_links.txt` |
| `ingestion/data_links/hubspot_dev_links.txt` | The result: 314 developer-documentation URLs |
| `ingestion/data_apis/hubspot_dev_fetch.py` | Downloaded one of those URLs to a local `.txt` |
| `auto-chunker/preprocessed_scrape.py` | Scraped the knowledge base and cleaned the markdown |
| `auto-chunker/chunker.py` | Shelled out to `npx` to chunk the cleaned markdown |
| `embed/embed.py`, `embed/parser.py` | Embedded the chunks on Ollama and parsed the chunk files back |
| `test_embedded_data/` | Five embedded articles, the output the spike was judged on |

## What replaced it, and where to look instead

| This | Now lives in |
|---|---|
| Scraping and cleaning | `backend/src/hubspot_scraper/` |
| Chunking, embedding, loading | `backend/src/ingestion_pipeline/` |
| Freshness and re-indexing | `backend/src/refresh/` |

## Why it does not run

`auto-chunker/preprocessed_scrape.py` imports `chunker.preprocess_markdown` and
`web_scrapping.hubspot_knowledge_base.hubspot_scraper`. Neither module is in
the repository: `preprocess_markdown` moved to
`backend/src/hubspot_scraper/preprocess_markdown.py` and the scraper moved to
`backend/src/hubspot_scraper/`. `auto-chunker/chunker.py` also needs an `npx`
package that was never pinned.

`embed/embed.py` and the two `ingestion/` scripts still work on their own terms
but write into directories relative to this folder that the repository no
longer has. Read them; do not wire them into anything.
