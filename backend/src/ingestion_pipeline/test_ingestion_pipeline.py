"""Behavioural checks for the reworked ingestion pipeline."""

import json
import os
import sys
import tempfile
import threading
import time
from pathlib import Path

import ingestion_pipeline.document as doc
import ingestion_pipeline.locks as locks
import ingestion_pipeline.service as service
from claude.model import ReviewedExternalEvidence
import requests
import ingestion_pipeline.embed as embed
import ingestion_pipeline.load_embeddings as loader
import ingestion_pipeline.retry as retry
from ingestion_pipeline.extract import extract_main_content
from ingestion_pipeline.preprocess_markdown import preprocess_markdown

FAILURES = []


class RecordingInventory:
    """Stands in for the inventory module so this suite writes to no database.

    service.ingest_external_evidence records a row for every document it
    indexes, through inventory.record, using DATABASE_URL. Every other stage
    here is already faked, so that one call was the only thing reaching a real
    server: running this file wrote https://x.test/... rows straight into
    whichever database the environment happened to point at, a production one
    included. Faking it makes the suite hermetic, and the calls it collects
    turn a silent side effect into something worth checking.
    """

    def __init__(self):
        self.calls = []

    def record(self, **kwargs):
        self.calls.append(kwargs)

    def dsn(self):
        return "postgresql://fake"


service.inventory = RecordingInventory()


def check(name, condition, detail=""):
    if condition:
        print(f"  PASS  {name}")
    else:
        print(f"  FAIL  {name} {detail}")
        FAILURES.append(name)


def redirect_dirs(root: Path):
    for attr in (
        "FETCHED_DIR",
        "CHUNK_DIR",
        "EMBEDDED_DIR",
        "LEDGER_DIR",
        "LOCK_DIR",
    ):
        target = root / attr.lower()
        target.mkdir(parents=True, exist_ok=True)
        setattr(doc, attr, target)


# ---------------------------------------------------------------- grouping
print("\n[1] group_reviews collapses duplicate URLs")
reviews = [
    ReviewedExternalEvidence("https://x.test/a/b", "A", "kept this"),
    ReviewedExternalEvidence("https://x.test/a/b", "A", "and this"),
    ReviewedExternalEvidence("https://x.test/c", "C", "other"),
    ReviewedExternalEvidence("", "bad", "no url"),
    ReviewedExternalEvidence("https://x.test/d", "D", ""),
    ReviewedExternalEvidence("https://x.test/e", "E", "   "),
]
docs = doc.group_reviews(reviews)
check("two documents from six reviews", len(docs) == 2, f"got {len(docs)}")
check("one document per link",
      sorted(d.key for d in docs)
      == sorted(doc.document_key(u) for u in ("https://x.test/a/b", "https://x.test/c")),
      [d.key for d in docs])
check("title carried",
      [d for d in docs if d.key == doc.document_key("https://x.test/a/b")][0].title == "A")
check("empty url dropped", all(d.url for d in docs))
check("a review the reviewer emptied is not fetched",
      not {"d", "e"} & {d.label for d in docs})

# ---------------------------------------------------------------- keys
print("\n[1b] a key names one document and only that document")
same_path = [
    "https://knowledge.hubspot.com/workflows/create-workflows",
    "https://developers.hubspot.com/workflows/create-workflows",
]
keys = [doc.document_key(u) for u in same_path]
check("two hosts sharing a path get different keys", keys[0] != keys[1], keys)
check("and both stay readable",
      all(k.startswith("workflows_create-workflows_") for k in keys), keys)

check("a query string is part of the address",
      doc.document_key("https://x.test/docs?page=2")
      != doc.document_key("https://x.test/docs?page=7"))
check("so is the case of a path",
      doc.document_key("https://x.test/Docs") != doc.document_key("https://x.test/docs"))

one_page = "https://x.test/a/b"
check("https and http are one page",
      doc.document_key(one_page) == doc.document_key("http://x.test/a/b"))
check("a trailing slash is one page",
      doc.document_key(one_page) == doc.document_key("https://x.test/a/b/"))
check("a host's case is one page",
      doc.document_key(one_page) == doc.document_key("https://X.TEST/a/b"))
check("a fragment is one page",
      doc.document_key(one_page) == doc.document_key("https://x.test/a/b#section"))

long_url = "https://x.test/" + "/".join(f"segment-{n}" for n in range(40))
long_key = doc.document_key(long_url)
check("a long path is truncated, not left unbounded",
      len(long_key) == doc.KEY_MAX_LENGTH, len(long_key))
check("and truncation still leaves the digest on the end",
      long_key != doc.document_key(long_url + "/one-more"), long_key)

check("a URL with no path falls back to the host",
      doc.document_key("https://x.test").startswith("x-test_"))

spellings = doc.group_reviews([
    ReviewedExternalEvidence(one_page, "A", "kept"),
    ReviewedExternalEvidence("http://x.test/a/b/", "A again", "kept"),
])
check("two spellings of one page are grouped into one document",
      len(spellings) == 1, [d.url for d in spellings])

# ---------------------------------------------------------------- atomic write
print("\n[2] atomic_write_text")
with tempfile.TemporaryDirectory() as tmp:
    target = Path(tmp) / "sub" / "f.md"
    doc.atomic_write_text(target, "hello")
    doc.atomic_write_text(target, "world")
    check("overwrites in place", target.read_text() == "world")
    leftovers = [p for p in target.parent.iterdir() if p.name != "f.md"]
    check("no temp files left behind", not leftovers, f"got {leftovers}")

# ---------------------------------------------------------------- locking
print("\n[3] document_lock excludes a second thread")
with tempfile.TemporaryDirectory() as tmp:
    lock_dir = Path(tmp)
    held = threading.Event()
    release = threading.Event()
    result = {}

    def holder():
        with locks.document_lock("k", lock_dir=lock_dir):
            held.set()
            release.wait(5)

    t = threading.Thread(target=holder)
    t.start()
    held.wait(5)

    start = time.monotonic()
    try:
        with locks.document_lock("k", timeout=0.5, lock_dir=lock_dir):
            result["got"] = True
    except locks.DocumentBusy:
        result["busy"] = True
    elapsed = time.monotonic() - start

    check("second acquirer is refused", result.get("busy") is True, result)
    check("refusal is bounded by timeout", elapsed < 2.0, f"{elapsed:.2f}s")
    release.set()
    t.join()

    with locks.document_lock("k", timeout=0.5, lock_dir=lock_dir):
        pass
    check("lock is reusable after release", True)
    check("lock file removed", not (lock_dir / "k.lock").exists())

print("\n[4] lock file alone excludes another process")
with tempfile.TemporaryDirectory() as tmp:
    lock_dir = Path(tmp)
    (lock_dir / "p.lock").write_text("99999\n")  # stands in for the other process
    try:
        with locks.document_lock("p", timeout=0.3, lock_dir=lock_dir):
            check("cross-process exclusion", False, "acquired a held lock")
    except locks.DocumentBusy:
        check("cross-process exclusion", True)

print("\n[5] a stale lock is reclaimed")
with tempfile.TemporaryDirectory() as tmp:
    lock_dir = Path(tmp)
    stale = lock_dir / "s.lock"
    stale.write_text("1\n")
    old = time.time() - (locks.STALE_SECONDS + 60)
    os.utime(stale, (old, old))
    try:
        with locks.document_lock("s", timeout=1.0, lock_dir=lock_dir):
            check("stale lock reclaimed", True)
    except locks.DocumentBusy:
        check("stale lock reclaimed", False)

# ---------------------------------------------------------------- extraction
print("\n[6] extraction keeps the article and drops the page furniture")

PAGE = """<html><body>
<nav><ul><li><a href="/">Home</a></li><li><a href="/login">Log in</a></li></ul></nav>
<aside><h3>Related</h3><p>Some other article.</p></aside>
<div>We use cookies to improve your experience.</div>
<main><article><h1>Create a workflow</h1>
<p>Set the enrollment trigger to &lt;your-portal-id&gt; before saving.</p>
<img src="/screenshot.png" alt="a screenshot">
<table><tr><th>Field</th><th>Meaning</th></tr><tr><td>delay</td><td>wait</td></tr></table>
</article></main>
<div>Chat with us</div>
<footer><p>Copyright 2026. All rights reserved.</p></footer>
</body></html>"""

article = preprocess_markdown(extract_main_content(PAGE, "https://x.test/a"))

check("the heading survives", "# Create a workflow" in article)
check("the body survives", "Set the enrollment trigger" in article)
check("tables survive", "| Field | Meaning |" in article.replace("  ", " "))
check("navigation is gone", "Log in" not in article, article)
check("the sidebar is gone", "Some other article" not in article, article)
check("the cookie notice is gone", "cookies" not in article.lower(), article)
check("the chat widget is gone", "Chat with us" not in article, article)
check("the footer is gone", "All rights reserved" not in article, article)
check("images are gone", "![" not in article and "screenshot" not in article, article)
check("a documentation placeholder is not mistaken for a tag",
      "<your-portal-id>" in article, article)

check("empty html yields nothing", extract_main_content("", "u") is None)
check("whitespace-only html yields nothing", extract_main_content("   \n  ", "u") is None)

# The syntactic pass runs on markdown from any source, including the fallback.
check("real html tags are still stripped",
      "<div" not in preprocess_markdown('Text <div class="x">more</div> here.'))
check("markdown images are stripped",
      preprocess_markdown("A ![alt](/x.png) B.").strip() == "A B.")
check("a real link is kept",
      "[docs](https://x.test/d)" in preprocess_markdown("See [docs](https://x.test/d)."))
check("code fences are left alone",
      preprocess_markdown("```py\nx  =  <tag>\n```").strip() == "```py\nx  =  <tag>\n```")

# Four leading spaces is an indented code block in markdown, so a converted
# callout is chunked as a code sample unless it is flattened first.
check("an indented callout is not left looking like code",
      preprocess_markdown("A sentence.\n\n    Permissions required\n\nNext.")
      == "A sentence.\n\nPermissions required\n\nNext.\n")
check("nested list indentation is kept",
      "    - nested" in preprocess_markdown("- one\n    - nested\n- two"))
check("an indented list continuation is kept",
      "    more text" in preprocess_markdown("- one\n    more text\n- two"))
check("indentation inside a fence is kept",
      preprocess_markdown("```py\n    indented = 1\n```").strip()
      == "```py\n    indented = 1\n```")

# ---------------------------------------------------------------- full pipeline
print("\n[7] only new links are ingested, and only once")
with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    redirect_dirs(root)

    calls = {"lookup": 0, "scrape": 0, "chunk": 0, "embed": 0, "load": 0}
    calls_lock = threading.Lock()
    loaded = []
    indexed = set()
    keys_to_urls = {}
    page_body = {"text": "Everything the page says about workflows."}

    def fake_indexed(dsn, collection, source_path):
        with calls_lock:
            calls["lookup"] += 1
        return source_path in indexed

    def fake_scrape(url, *a, overwrite=False, **kw):
        with calls_lock:
            calls["scrape"] += 1
        key = doc.document_key(url)
        keys_to_urls[key] = url
        path = doc.FETCHED_DIR / f"{key}.md"
        doc.write_if_changed(
            path, f"---\nsource_url: {url}\n---\n\n" + page_body["text"]
        )
        return path

    def fake_chunk(md_path, *a, **kw):
        with calls_lock:
            calls["chunk"] += 1
        path = doc.CHUNK_DIR / f"{md_path.stem}-chunks.txt"
        doc.atomic_write_text(path, "report")
        return path

    def fake_embed(chunk_path, *a, **kw):
        with calls_lock:
            calls["embed"] += 1
        time.sleep(0.2)  # embedding is the slow stage; widen the race window
        path = doc.EMBEDDED_DIR / f"{chunk_path.stem.removesuffix('-chunks')}.json"
        doc.atomic_write_text(path, "[]")
        return path

    in_flight = {"now": 0, "peak": 0}

    def fake_load(path, dsn):
        with calls_lock:
            calls["load"] += 1
            loaded.append(path.stem)
            in_flight["now"] += 1
            in_flight["peak"] = max(in_flight["peak"], in_flight["now"])
        time.sleep(0.05)  # hold the stage open long enough for an overlap to show
        with calls_lock:
            in_flight["now"] -= 1
            indexed.add(keys_to_urls[path.stem])
        return 7

    service.source_is_indexed = fake_indexed
    service.scrape_url = fake_scrape
    service.chunk_file = fake_chunk
    service.embed_chunk_file = fake_embed
    service.load_file_into_db = fake_load

    one = [ReviewedExternalEvidence("https://x.test/a/b", "A", "worth keeping")]

    total = service.ingest_external_evidence(one)
    check("a new link is ingested", total == 7, total)
    check("every stage ran once", list(calls.values()) == [1, 1, 1, 1, 1], calls)
    check("the load writes the document it was given",
          loaded == [doc.document_key("https://x.test/a/b")], loaded)
    check("no model is reached on the way to the index",
          not hasattr(service, "summarize_page"))

    before = dict(calls)
    total = service.ingest_external_evidence(one)
    check("a link already in the index writes nothing", total == 0, total)
    check("and is not fetched, chunked, embedded or loaded",
          (calls["scrape"], calls["chunk"], calls["embed"], calls["load"])
          == (before["scrape"], before["chunk"], before["embed"], before["load"]),
          calls)
    check("the index lookup is the only cost",
          calls["lookup"] - before["lookup"] == 1, calls)

    # A page that changed behind a link already in the index is still skipped.
    # Noticing that is the corpus sweep's job, not the request's.
    page_body["text"] = "The page has been rewritten since."
    before = dict(calls)
    check("a changed page behind a known link is still skipped",
          service.ingest_external_evidence(one) == 0)
    check("still nothing fetched", calls["scrape"] == before["scrape"], calls)

    # Concurrency: eight threads, one new document, at once.
    fresh = [ReviewedExternalEvidence("https://x.test/c/d", "C", "keep")]
    before = dict(calls)
    results = []
    results_lock = threading.Lock()

    def worker():
        value = service.ingest_external_evidence(fresh)
        with results_lock:
            results.append(value)

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    check("8 concurrent requests embed a new document once",
          calls["embed"] - before["embed"] == 1, calls)
    check("and write it once",
          calls["load"] - before["load"] == 1, calls)
    check("no two requests write the document at the same time",
          in_flight["peak"] == 1, f"peak {in_flight['peak']}")
    check("exactly one request did the work, the rest skipped",
          results.count(7) == 1 and set(results) <= {0, 7}, results)

    # Two new documents in one request still both run.
    two = [
        ReviewedExternalEvidence("https://x.test/p/one", "One", "keep"),
        ReviewedExternalEvidence("https://x.test/p/two", "Two", "keep"),
    ]
    before = dict(calls)
    service.inventory.calls.clear()
    total = service.ingest_external_evidence(two)
    # Two writes per document: a row with no hash before the chunks, so a
    # crash between the two transactions still leaves one, then the completed
    # row after them.
    placeholders = [r for r in service.inventory.calls if not r["content_hash"]]
    rows = [r for r in service.inventory.calls if r["content_hash"]]
    check("a row is recorded for every document indexed",
          len(rows) == 2, len(rows))
    check("each one was written first without a hash, before its chunks",
          sorted(r["source_path"] for r in placeholders)
          == sorted(r["source_path"] for r in rows),
          len(placeholders))
    check("and it carries the url, the key and the chunk count",
          all(r["source_path"] == r["source_url"] and r["document_key"]
              and r["chunk_count"] == 7 for r in rows),
          rows[:1])
    check("with the origin that routes its refresh back through this pipeline",
          {r["origin"] for r in rows} == {service.COLLECTION},
          {r["origin"] for r in rows})
    check("distinct new documents both ingest", total == 14, total)
    check("two embeds for two documents", calls["embed"] - before["embed"] == 2, calls)

    # A page that could not be fetched stops before the index.
    service.scrape_url = lambda url, *a, **kw: None
    before = dict(calls)
    check("a page that could not be fetched is not ingested",
          service.ingest_external_evidence(
              [ReviewedExternalEvidence("https://x.test/p/three", "Three", "keep")]
          ) == 0)
    check("and never reaches the database", calls["load"] == before["load"], calls)
    service.scrape_url = fake_scrape

# ---------------------------------------------------------------- retries
print("\n[8] retries repeat transient failures only")

attempts = {"n": 0}


def flaky():
    attempts["n"] += 1
    if attempts["n"] < 3:
        raise requests.ConnectionError("connection reset")
    return "ok"


result = retry.with_retries(
    flaky,
    description="flaky",
    should_retry=retry.is_transient_http,
    base_delay=0.01,
)
check("succeeds after transient failures", result == "ok" and attempts["n"] == 3)

attempts["n"] = 0


def permanent():
    attempts["n"] += 1
    response = requests.Response()
    response.status_code = 404
    raise requests.HTTPError("model not found", response=response)


try:
    retry.with_retries(
        permanent,
        description="permanent",
        should_retry=retry.is_transient_http,
        base_delay=0.01,
    )
    check("permanent failure is not retried", False, "no raise")
except requests.HTTPError:
    check("permanent failure is not retried", attempts["n"] == 1, attempts)

attempts["n"] = 0


def always_down():
    attempts["n"] += 1
    raise requests.ConnectionError("down")


try:
    retry.with_retries(
        always_down,
        description="down",
        should_retry=retry.is_transient_http,
        attempts=3,
        base_delay=0.01,
    )
    check("gives up and re-raises", False, "no raise")
except requests.ConnectionError:
    check("gives up and re-raises", attempts["n"] == 3, attempts)

check("5xx is transient", retry.is_transient_http(
    requests.HTTPError("boom", response=type("R", (), {"status_code": 503})())))
check("bad api key is not a transient fetch",
      not retry.is_transient_fetch(Exception("Invalid API key")))

# ---------------------------------------------------------------- heartbeat
print("\n[9] a held lock is kept warm")
with tempfile.TemporaryDirectory() as tmp:
    lock_dir = Path(tmp)
    beat = locks._Heartbeat(lock_dir / "h.lock", interval=0.05)
    (lock_dir / "h.lock").write_text("1\n")
    old = time.time() - 600
    os.utime(lock_dir / "h.lock", (old, old))

    beat.start()
    time.sleep(0.25)
    refreshed = time.time() - (lock_dir / "h.lock").stat().st_mtime
    beat.stop()

    check("heartbeat refreshes the lock mtime", refreshed < 5, f"{refreshed:.0f}s old")
    check("stale window is a multiple of the heartbeat",
          locks.STALE_SECONDS > locks.HEARTBEAT_SECONDS * 2)

    settled = (lock_dir / "h.lock").stat().st_mtime
    time.sleep(0.2)
    check("heartbeat stops on release",
          (lock_dir / "h.lock").stat().st_mtime == settled)

# ---------------------------------------------------------------- embeddings
print("\n[10] bad embeddings fail loudly and write nothing")

CHUNK_REPORT = (
    "auto-embed chunk preview\n\n"
    "--------------------------------------------------------------------------------\n"
    "CHUNK 1 OF 1\n"
    "ID: aaaa1111bbbb2222\n"
    "Tokens: 10\n"
    'Metadata: {"headerPath":["Title"],"sourcePath":"/nonexistent/x.md","chunkIndex":0}\n'
    "--------------------------------------------------------------------------------\n"
    "Some chunk text.\n"
)


class FakeResponse:
    def __init__(self, payload):
        self._payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self._payload


class FakeSession:
    def __init__(self, payload):
        self._payload = payload
        self.calls = 0

    def post(self, *a, **kw):
        self.calls += 1
        return FakeResponse(self._payload)


with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    redirect_dirs(root)
    report = root / "doc-chunks.txt"
    report.write_text(CHUNK_REPORT, encoding="utf-8")

    wrong = FakeSession({"embedding": [0.1, 0.2, 0.3]})
    embed._session = lambda: wrong
    out = embed.embed_chunk_file(report, output_dir=root / "emb")
    check("wrong dimension returns None", out is None)
    check("no partial JSON written", not (root / "emb" / "doc.json").exists())
    check("dimension error is not retried", wrong.calls == 1, wrong.calls)

    missing = FakeSession({"error": "model not found"})
    embed._session = lambda: missing
    check("missing embedding key returns None",
          embed.embed_chunk_file(report, output_dir=root / "emb") is None)

    good = FakeSession({"embedding": [0.0] * embed.EXPECTED_DIMENSION})
    embed._session = lambda: good
    out = embed.embed_chunk_file(report, output_dir=root / "emb", title="A Title")
    check("valid embedding is written", out is not None and out.exists())
    written = json.loads(out.read_text(encoding="utf-8"))
    check("title lands in metadata", written[0]["metadata"]["title"] == "A Title")
    check("embedding has the expected width",
          len(written[0]["embedding"]) == embed.EXPECTED_DIMENSION)

# ------------------------------------------------------- resume after failure
print("\n[11] a database failure does not throw away the embeddings")
with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    redirect_dirs(root)

    calls = {"embed": 0, "load": 0}
    fail_load = {"yes": True}

    def fake_scrape(url, *a, **kw):
        path = doc.FETCHED_DIR / f"{doc.document_key(url)}.md"
        doc.write_if_changed(path, f"---\nsource_url: {url}\n---\n\nPage text.\n")
        return path

    def fake_chunk(md_path, *a, **kw):
        path = doc.CHUNK_DIR / f"{md_path.stem}-chunks.txt"
        doc.atomic_write_text(path, "report")
        return path

    def fake_embed(chunk_path, *a, **kw):
        calls["embed"] += 1
        path = doc.EMBEDDED_DIR / f"{chunk_path.stem.removesuffix('-chunks')}.json"
        doc.atomic_write_text(path, "[]")
        return path

    def fake_load(path, dsn):
        calls["load"] += 1
        if fail_load["yes"]:
            raise RuntimeError("postgres is down")
        return 5

    # The document never lands, so the index lookup keeps saying it is new and
    # the retry below is reached rather than skipped.
    service.source_is_indexed = lambda dsn, collection, source_path: False
    service.scrape_url = fake_scrape
    service.chunk_file = fake_chunk
    service.embed_chunk_file = fake_embed
    service.load_file_into_db = fake_load

    failing = doc.ExternalDocument("https://x.test/db/fail", "T")
    one = [ReviewedExternalEvidence(failing.url, failing.title, "keep")]

    total = service.ingest_external_evidence(one)
    check("database failure returns zero, not an exception", total == 0)
    check("no ledger written on failure", not failing.ledger_path.exists())
    check("embeddings survive on disk", failing.embedded_path.exists())

    fail_load["yes"] = False
    total = service.ingest_external_evidence(one)
    check("retry succeeds", total == 5, total)
    # The expensive stage is not repeated: the page did not move, so the
    # vectors computed before the database refused them are still the vectors
    # for this text.
    check("retry reuses the embeddings instead of redoing them",
          calls["embed"] == 1, calls)
    check("ledger written once it commits", failing.ledger_path.exists())

    # Once the load commits, source_is_indexed answers True for this URL and
    # _run_stages returns at its first line, so nothing will read the page, the
    # chunk report or the vectors again. Keeping them would cost disk forever.
    check("fetched page cleared after a successful ingest",
          not failing.fetched_path.exists())
    check("chunk report cleared after a successful ingest",
          not failing.chunk_path.exists())
    check("embeddings cleared after a successful ingest",
          not failing.embedded_path.exists())
    # The ledger is the exception: it records what text was indexed, which is
    # what a freshness sweep needs.
    check("ledger is kept", failing.ledger_path.exists())

print("\n[12] unchanged content is not rewritten")
with tempfile.TemporaryDirectory() as tmp:
    target = Path(tmp) / "f.md"
    doc.atomic_write_text(target, "same")
    old = time.time() - 500
    os.utime(target, (old, old))

    check("no write when identical", doc.write_if_changed(target, "same") is False)
    check("mtime preserved", abs(target.stat().st_mtime - old) < 1)
    check("writes when different", doc.write_if_changed(target, "other") is True)
    check("content updated", target.read_text() == "other")

# ------------------------------------------------- writing a document's chunks
print("\n[13] chunks and manifest are written together or not at all")


class FakeCursor:
    def __init__(self, journal):
        self._journal = journal
        self.rowcount = 3

    def execute(self, sql, params=None):
        self._journal.append(("execute", sql, params))

    def executemany(self, sql, rows):
        self._journal.append(("executemany", sql, list(rows)))

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeConnection:
    def __init__(self, journal):
        self._journal = journal

    def cursor(self):
        return FakeCursor(self._journal)

    def commit(self):
        self._journal.append(("commit", "", None))

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakePsycopg:
    def __init__(self):
        self.journal = []

    def connect(self, dsn):
        self.journal.append(("connect", dsn, None))
        return FakeConnection(self.journal)


def embedded_json(path: Path, url: str, chunks: int = 2) -> Path:
    payload = [
        {
            "collection": "external_evidence",
            "chunk_id": f"chunk{index}",
            "manifest_path": "/app/chunked_pages/a_b-chunks.txt",
            "source_path": url,
            "source_name": "a_b",
            "chunk_index": index,
            "token_count": 10,
            "header_path": ["A Title"],
            "header_text": "A Title",
            "content": f"body {index}",
            "metadata": {},
            "embedding_model": "qwen3-embedding:4b",
            "embedding": [0.0, 1.0],
        }
        for index in range(chunks)
    ]
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    url = "https://x.test/a/b"
    json_path = embedded_json(root / "a_b.json", url)

    real_psycopg = loader.psycopg
    fake = FakePsycopg()
    loader.psycopg = fake

    try:
        count = loader.load_file_into_db(json_path, "postgresql://fake")
        statements = [entry for entry in fake.journal if entry[0] in ("execute", "executemany")]

        check("all chunks reported", count == 2, count)
        check("the chunks are inserted",
              statements and "INSERT INTO document_chunks" in statements[0][1],
              statements[0][1][:40] if statements else "none")
        check("nothing is deleted, because only new documents reach here",
              not any("DELETE" in entry[1] for entry in fake.journal))
        check("chunks and manifest share one transaction",
              [entry[0] for entry in fake.journal].count("connect") == 1
              and [entry[0] for entry in fake.journal].count("commit") == 1,
              [entry[0] for entry in fake.journal])
        check("the manifest is written last",
              "INSERT INTO ingestion_manifest" in statements[-1][1],
              statements[-1][1][:40])

        fake.journal.clear()
        empty = root / "empty.json"
        empty.write_text("[]", encoding="utf-8")
        check("an empty embedding file loads nothing",
              loader.load_file_into_db(empty, "postgresql://fake") == 0)
        check("and writes nothing at all", not fake.journal)
    finally:
        loader.psycopg = real_psycopg

print()
if FAILURES:
    print(f"{len(FAILURES)} FAILED: {FAILURES}")
    sys.exit(1)
print("all checks passed")
