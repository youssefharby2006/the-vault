# The Ingestion Pipeline

How raw documents become searchable knowledge.

---

## The problem this solves

Knowledge sitting in 2,000 web pages, PDFs and Word files cannot be searched by
meaning. It has to be collected, cleaned, cut into sensible pieces, and turned
into a form a machine can compare against a question.

Do that badly and everything downstream suffers. A passage cut in the middle of
a table, or a page stored with its navigation menu attached, produces an answer
that looks fine and is subtly wrong.

---

## The five stages

Every document, whatever its source, goes through the same path:

| Stage | What happens |
|---|---|
| **Collect** | Fetch the page or read the uploaded file |
| **Clean** | Strip navigation, footers and boilerplate; keep the real content |
| **Cut** | Split into passages that each make sense on their own |
| **Encode** | Turn each passage into a numeric form that captures its meaning |
| **Store** | Write to the database, all at once or not at all |

The same five stages serve HubSpot documentation, ClickUp tasks, and uploaded
reports. One pipeline, several sources. Adding a source means writing a
collector, not rebuilding the machinery.

---

## Cutting documents up is where the craft is

This gets more attention than anything else in the pipeline, because a badly cut
passage is worse than no passage.

**The order of operations is fixed:** strip boilerplate, split on headings,
separate prose from code from tables, clean markup on prose and tables only,
then cut each kind by its own rules.

**Each kind is cut differently:**

- **Prose** splits at around 1,200 characters, with a 150-character overlap so a
  sentence spanning a boundary is not lost to both halves
- **Tables** repeat their header row on every piece, so a fragment retrieved on
  its own still says what its columns mean
- **Code blocks** are never split. They stay whole up to a hard ceiling, because
  half a code sample is misleading in a way half a paragraph is not

**Every passage remembers where it came from:** its document, its heading path,
its position. That is what lets an answer cite "this section, of this article"
rather than pointing vaguely at a page.

---

## Knowing what has changed

Every document carries a fingerprint of its content. That fingerprint is what
decides whether anything needs redoing, and it saves substantial cost.

One detail worth telling, because it illustrates the class of problem:
HubSpot's site serves the same article with two different invisible space
characters depending on which server answers. To a reader the two versions are
identical. To a naive fingerprint they are different documents, and more than
half our corpus appeared to change every single week, triggering a full
re-encode to store text nobody could tell apart.

The fingerprint now treats those spaces as equivalent. There is exactly one
fingerprint function in the codebase, shared by everything, because two
functions that merely happened to agree is precisely how they stopped agreeing.

---

## Nothing is ever half-updated

When a document changes, its old passages are removed and its new ones written
in a single all-or-nothing operation. There is no window where a document exists
in the search index as half old and half new.

If the encoder fails partway through a document, nothing is written at all and
the previous version stays live. A partial document would look complete to the
system while silently missing most of its content, which is the worst kind of
failure: invisible.

---

## Uploaded reports are handled separately, on purpose

A consultant can upload a PDF or Word report and have a task list extracted from
it. That document is **never silently merged into the company knowledge base.**

The extracted tasks are presented for human review, each linked back to the
section it came from. Nothing is exported until someone explicitly confirms. If
the report contains no real tasks, the system returns an empty list rather than
inventing plausible ones.

The reason is trust. Knowledge that everyone searches should not grow by
accident from one person's upload.

---

## What we run on

A single Mac mini shared by everything: the writer, the encoder, the database.
That constraint shapes every choice. Work is queued rather than run in parallel,
so the system slows down under load instead of failing or truncating answers.

Current scale:

| | |
|---|---|
| HubSpot documents indexed | **2,107** |
| Searchable passages | **16,155** |
| Fingerprinted for change detection | all of them |
| Steady-state weekly cost | near zero, only what changed |

Three consecutive passes over unchanged documents settled at zero writes, which
is the evidence that change detection works.

---

## A recent improvement worth naming

Until this week, useful facts about a document (which client, which project,
which status) were recorded once at the document level and never travelled down
to the individual passages. They were stored and inert.

They now reach every passage, which is what makes filtered search possible:
"only tasks for this client", "only this type of work". The change was made
carefully so that the two other sources sharing this machinery produce output
identical to before, held in place by tests.

---

## Where it stands

Working: the full path from source to searchable knowledge, change detection,
atomic updates, and report upload with reviewable extraction.

Known gaps: the passage-cutting logic has no automated tests of its own, and one
large pre-computed data file lives in version control because nothing in the
repository can regenerate it.
