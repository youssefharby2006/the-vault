"""References to what a task links to, and reading one on request.

A task links to documents the corpus cannot hold: a Google Sheet in the
brief, a Loom in a comment, a web page in the thread. Uploaded files are not
among them; the poll ingests those. For the external ones a reference is kept
per link, keyed on the task, so that a consultant can ask `/attachment` and
have the Vault open exactly the ones they name and answer from what they hold.

Reading never leaves the machine. The local model reads the opened file
window by window and returns the passages that bear on each question, and
the local writer answers from them. No sanitizer, because there is nothing
to sanitize it for, and no model outside this machine (ruled 2026-09-06).
"""
