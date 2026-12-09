"""Keeping the corpus in step with the sources it came from (FR-22 to FR-25).

    config.py    what a deployment decides: when it runs, how much it may do
    fetch.py     one conditional HTTP request, and what its answer means
    sweep.py     the decision per document, and the pass over a collection
    schedule.py  the weekend-only loop

Almost none of the work is new. Fetching, chunking, embedding, the atomic
replace and the inventory all exist already and were written with this sweep in
mind: `load_embeddings.replace_file_into_db` says so in its own docstring, and
`ingestion_pipeline.service` explains why refreshing does not belong in the path
a person is waiting on. This module is the part that was missing, which is
deciding *which* documents need that work and when.
"""
